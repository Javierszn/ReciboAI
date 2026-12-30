from collections import defaultdict
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from starlette.concurrency import run_in_threadpool

from reciboai.application.dto import (
    CategoryTotal,
    ReceiptFilters,
    ReceiptPage,
    ReceiptPatch,
    ReceiptResponse,
    ReceiptSummary,
)
from reciboai.application.errors import DuplicateReceipt, IncompleteReceipt, InvalidTransition
from reciboai.application.ports import (
    ExcelExporter,
    FileStorage,
    ReceiptExtractor,
    ReceiptRepository,
    Upload,
)
from reciboai.domain.receipts import (
    Category,
    DocumentKind,
    ExtractionMode,
    Receipt,
    ReceiptData,
    ReceiptSource,
    ReceiptStatus,
    file_digest,
    spei_key,
)

FINAL_STATUSES = {ReceiptStatus.CONFIRMED, ReceiptStatus.DISCARDED}
REQUIRED_LABELS = {
    "receipt_date": "fecha",
    "total_amount": "importe",
    "currency": "moneda",
    "reference_or_folio": "folio SPEI",
}


class ReceiptService:
    def __init__(
        self,
        repository: ReceiptRepository,
        storage: FileStorage,
        extractor: ReceiptExtractor,
        exporter: ExcelExporter,
        *,
        min_confidence: float,
        timezone: ZoneInfo,
        enqueue_webhook: bool,
    ) -> None:
        self.repository = repository
        self.storage = storage
        self.extractor = extractor
        self.exporter = exporter
        self.min_confidence = min_confidence
        self.timezone = timezone
        self.enqueue_webhook = enqueue_webhook

    @property
    def mode(self) -> ExtractionMode:
        return self.extractor.mode

    async def extract(self, name: str, content: bytes, source: ReceiptSource) -> Receipt:
        upload = await run_in_threadpool(self.storage.validate, name, content)
        digest = await run_in_threadpool(file_digest, content)
        try:
            await run_in_threadpool(self._check_duplicate, digest)
            result = await self.extractor.extract(upload)
            data = result.data
            now = datetime.now(UTC)
            status = ReceiptStatus.PENDING_CONFIRMATION
            if (
                data.confidence < self.min_confidence
                or data.missing_confirmation_fields()
                or data.document_kind is DocumentKind.OTHER
            ):
                status = ReceiptStatus.NEEDS_REVIEW
            receipt = Receipt(
                id=uuid4(),
                data=data,
                status=status,
                mode=result.mode,
                source=source,
                file_name=upload.name,
                media_type=upload.media_type,
                sha256=digest,
                created_at=now,
                updated_at=now,
            )
            await run_in_threadpool(self._save, receipt, upload)
        except DuplicateReceipt as exc:
            await run_in_threadpool(
                self.repository.record_duplicate, exc.existing_receipt_id, exc.duplicate_by, source
            )
            raise
        return receipt

    def _check_duplicate(self, digest: str, spei: str | None = None) -> None:
        existing = self.repository.find_duplicate(digest, spei)
        if existing is not None:
            raise DuplicateReceipt(*existing)

    def _save(self, receipt: Receipt, upload: Upload) -> None:
        self._check_duplicate(receipt.sha256, spei_key(receipt.data))
        self.storage.save(receipt.id, upload)
        try:
            self.repository.add(receipt)
        except Exception:
            self.storage.delete(receipt.id, receipt.media_type)
            raise

    def get(self, receipt_id: UUID) -> Receipt:
        return self.repository.get(receipt_id)

    def page(self, filters: ReceiptFilters, limit: int, offset: int) -> ReceiptPage:
        receipts, total = self.repository.page(filters, limit, offset)
        return ReceiptPage(
            items=[ReceiptResponse.from_receipt(receipt) for receipt in receipts],
            total=total,
            limit=limit,
            offset=offset,
        )

    def summary(self, filters: ReceiptFilters) -> ReceiptSummary:
        return self.repository.summary(filters)

    def patch(self, receipt_id: UUID, patch: ReceiptPatch) -> Receipt:
        def change(receipt: Receipt) -> Receipt:
            changes = patch.model_dump(exclude_unset=True, exclude={"status"})
            data = ReceiptData.model_validate(receipt.data.model_dump() | changes)
            status = patch.status or receipt.status
            if data == receipt.data and status == receipt.status:
                return receipt
            if receipt.status in FINAL_STATUSES:
                raise InvalidTransition(
                    "Solo se pueden editar comprobantes pendientes de confirmación."
                )
            if (
                patch.status is not None
                and status not in FINAL_STATUSES
                and status != receipt.status
            ):
                raise InvalidTransition("Selecciona Confirmed o Discarded para cambiar el estado.")
            if status is ReceiptStatus.CONFIRMED and (
                missing := data.missing_confirmation_fields()
            ):
                fields = ", ".join(REQUIRED_LABELS[name] for name in missing)
                raise IncompleteReceipt(f"Completa estos campos antes de confirmar: {fields}.")
            return replace(receipt, status=status, data=data, updated_at=datetime.now(UTC))

        return self.repository.update(receipt_id, change, enqueue_webhook=self.enqueue_webhook)

    def original(self, receipt_id: UUID) -> tuple[Receipt, Path]:
        receipt = self.repository.get(receipt_id)
        return receipt, self.storage.path_for(receipt.id, receipt.media_type)

    def export(
        self, format_: Literal["xlsx", "csv"], filters: ReceiptFilters | None = None
    ) -> bytes:
        receipts = self.repository.confirmed(filters or ReceiptFilters())
        return self.exporter.xlsx(receipts) if format_ == "xlsx" else self.exporter.csv(receipts)

    def monthly_summary(self) -> tuple[date, list[CategoryTotal]]:
        first = datetime.now(self.timezone).date().replace(day=1)
        next_month = date(first.year + first.month // 12, first.month % 12 + 1, 1)
        totals: dict[tuple[Category, str], Decimal] = defaultdict(Decimal)
        for receipt in self.repository.confirmed(
            ReceiptFilters(from_date=first), before=next_month
        ):
            data = receipt.data
            if data.total_amount is not None and data.currency is not None:
                totals[data.category, data.currency] += data.total_amount
        return first, [
            CategoryTotal(category=category, currency=currency, total=amount)
            for (category, currency), amount in sorted(totals.items())
        ]
