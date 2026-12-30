from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Protocol
from uuid import UUID

from reciboai.application.dto import ReceiptFilters, ReceiptSummary
from reciboai.domain.receipts import ExtractionMode, Receipt, ReceiptData, ReceiptSource


@dataclass(frozen=True, slots=True)
class Upload:
    name: str
    media_type: str
    content: bytes


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    data: ReceiptData
    mode: ExtractionMode


@dataclass(frozen=True, slots=True)
class WebhookDelivery:
    receipt: Receipt
    attempt: int


class ReceiptExtractor(Protocol):
    @property
    def mode(self) -> ExtractionMode: ...

    async def extract(self, upload: Upload) -> ExtractionResult: ...


class FileStorage(Protocol):
    def validate(self, name: str, content: bytes) -> Upload: ...

    def save(self, receipt_id: UUID, upload: Upload) -> None: ...

    def delete(self, receipt_id: UUID, media_type: str) -> None: ...

    def path_for(self, receipt_id: UUID, media_type: str) -> Path: ...


class ExcelExporter(Protocol):
    def xlsx(self, receipts: Sequence[Receipt]) -> bytes: ...

    def csv(self, receipts: Sequence[Receipt]) -> bytes: ...


class WebhookNotifier(Protocol):
    async def notify(self, receipt: Receipt) -> None: ...


class ReceiptRepository(Protocol):
    def get(self, receipt_id: UUID) -> Receipt: ...

    def find_duplicate(self, digest: str, spei: str | None = None) -> tuple[UUID, str] | None: ...

    def add(self, receipt: Receipt) -> None: ...

    def record_duplicate(self, receipt_id: UUID, reason: str, source: ReceiptSource) -> None: ...

    def update(
        self, receipt_id: UUID, change: Callable[[Receipt], Receipt], *, enqueue_webhook: bool
    ) -> Receipt: ...

    def page(
        self, filters: ReceiptFilters, limit: int, offset: int
    ) -> tuple[list[Receipt], int]: ...

    def summary(self, filters: ReceiptFilters) -> ReceiptSummary: ...

    def confirmed(
        self, filters: ReceiptFilters, *, before: date | None = None
    ) -> list[Receipt]: ...


class WebhookQueue(Protocol):
    def claim(self) -> WebhookDelivery | None: ...

    def delivered(self, receipt_id: UUID, attempt: int) -> None: ...

    def retry(self, receipt_id: UUID, attempt: int) -> None: ...
