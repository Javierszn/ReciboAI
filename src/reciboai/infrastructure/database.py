import unicodedata
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from sqlite3 import Connection
from uuid import UUID

from sqlalchemy import (
    JSON,
    ColumnElement,
    DateTime,
    ForeignKey,
    Index,
    String,
    create_engine,
    event,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from reciboai.application.dto import CategoryTotal, ReceiptFilters, ReceiptSummary
from reciboai.application.errors import DuplicateReceipt, ReceiptNotFound
from reciboai.application.ports import WebhookDelivery
from reciboai.domain.receipts import (
    Category,
    ExtractionMode,
    Receipt,
    ReceiptData,
    ReceiptSource,
    ReceiptStatus,
    spei_key,
)


class Base(DeclarativeBase):
    pass


class ReceiptRow(Base):
    __tablename__ = "receipts"
    __table_args__ = (Index("ix_receipts_status_created_at", "status", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    spei_folio: Mapped[str | None] = mapped_column(String(120), unique=True)
    data: Mapped[dict[str, object]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(24))
    mode: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16))
    file_name: Mapped[str] = mapped_column(String(180))
    media_type: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime())


class WebhookRow(Base):
    __tablename__ = "webhook_outbox"

    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipts.id"), primary_key=True)
    attempts: Mapped[int] = mapped_column(default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(), index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime())


class DuplicateAttempt(Base):
    __tablename__ = "duplicate_attempts"

    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipts.id"), index=True)
    reason: Mapped[str] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime())


def _fold(value: str | None) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", value or "").casefold()
        if not unicodedata.combining(char)
    )


def _conditions(filters: ReceiptFilters) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    document_date = ReceiptRow.data["receipt_date"].as_string()
    if filters.status is not None:
        conditions.append(ReceiptRow.status == filters.status.value)
    if filters.category is not None:
        conditions.append(ReceiptRow.data["category"].as_string() == filters.category.value)
    if filters.from_date is not None:
        conditions.append(document_date >= filters.from_date.isoformat())
    if filters.to_date is not None:
        conditions.append(document_date <= filters.to_date.isoformat())
    if query := _fold(filters.q.strip()):
        conditions.append(
            or_(
                *(
                    func.reciboai_fold(ReceiptRow.data[field].as_string()).contains(
                        query, autoescape=True
                    )
                    for field in ("merchant_or_bank", "tax_id_or_rfc", "reference_or_folio")
                )
            )
        )
    return conditions


def _receipt(row: ReceiptRow) -> Receipt:
    return Receipt(
        id=UUID(row.id),
        data=ReceiptData.model_validate(row.data),
        status=ReceiptStatus(row.status),
        mode=ExtractionMode(row.mode),
        source=ReceiptSource(row.source),
        file_name=row.file_name,
        media_type=row.media_type,
        sha256=row.sha256,
        created_at=row.created_at.replace(tzinfo=UTC),
        updated_at=row.updated_at.replace(tzinfo=UTC),
    )


class SQLiteRepository:
    def __init__(self, database: Path) -> None:
        self.engine = create_engine(
            URL.create("sqlite+pysqlite", database=str(database.resolve())), hide_parameters=True
        )

        @event.listens_for(self.engine, "connect")
        def set_pragmas(connection: Connection, _: object) -> None:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")
            connection.create_function("reciboai_fold", 1, _fold, deterministic=True)

        self.sessions = sessionmaker(self.engine)

    def initialize(self) -> None:
        with self.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        Base.metadata.create_all(self.engine)

    def close(self) -> None:
        self.engine.dispose()

    def ping(self) -> None:
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1 FROM receipts LIMIT 1"))

    def _get(self, session: Session, receipt_id: UUID) -> ReceiptRow:
        row = session.get(ReceiptRow, str(receipt_id))
        if row is None:
            raise ReceiptNotFound("No se encontró el comprobante solicitado.")
        return row

    def get(self, receipt_id: UUID) -> Receipt:
        with self.sessions() as session:
            return _receipt(self._get(session, receipt_id))

    def find_duplicate(self, digest: str, spei: str | None = None) -> tuple[UUID, str] | None:
        query = (
            select(ReceiptRow.id, ReceiptRow.sha256)
            .where(
                ReceiptRow.sha256 == digest
                if spei is None
                else or_(ReceiptRow.sha256 == digest, ReceiptRow.spei_folio == spei)
            )
            .order_by((ReceiptRow.sha256 == digest).desc())
            .limit(1)
        )
        with self.sessions() as session:
            result = session.execute(query).first()
        if result is None:
            return None
        return UUID(result.id), "sha256" if result.sha256 == digest else "reference_or_folio"

    def add(self, receipt: Receipt) -> None:
        key = spei_key(receipt.data)
        try:
            with self.sessions.begin() as session:
                session.add(
                    ReceiptRow(
                        id=str(receipt.id),
                        sha256=receipt.sha256,
                        spei_folio=key,
                        data=receipt.data.model_dump(mode="json"),
                        status=receipt.status.value,
                        mode=receipt.mode.value,
                        source=receipt.source.value,
                        file_name=receipt.file_name,
                        media_type=receipt.media_type,
                        created_at=receipt.created_at,
                        updated_at=receipt.updated_at,
                    )
                )
        except IntegrityError:
            if duplicate := self.find_duplicate(receipt.sha256, key):
                raise DuplicateReceipt(*duplicate) from None
            raise

    def record_duplicate(self, receipt_id: UUID, reason: str, source: ReceiptSource) -> None:
        with self.sessions.begin() as session:
            session.add(
                DuplicateAttempt(
                    receipt_id=str(receipt_id),
                    reason=reason,
                    source=source.value,
                    created_at=datetime.now(UTC),
                )
            )

    def update(
        self, receipt_id: UUID, change: Callable[[Receipt], Receipt], *, enqueue_webhook: bool
    ) -> Receipt:
        with self.sessions.begin() as session:
            # Serialize the read, transition and outbox insert with other writers.
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = self._get(session, receipt_id)
            original = _receipt(row)
            receipt = change(original)
            if receipt == original:
                return receipt
            key = spei_key(receipt.data)
            if key is not None and key != row.spei_folio:
                duplicate = session.scalar(
                    select(ReceiptRow.id).where(ReceiptRow.spei_folio == key)
                )
                if duplicate is not None:
                    raise DuplicateReceipt(UUID(duplicate), "reference_or_folio")
            row.spei_folio = key
            row.data = receipt.data.model_dump(mode="json")
            row.status = receipt.status.value
            row.updated_at = receipt.updated_at
            if enqueue_webhook and receipt.status is ReceiptStatus.CONFIRMED:
                session.add(WebhookRow(receipt_id=row.id, available_at=receipt.updated_at))
            return receipt

    def page(self, filters: ReceiptFilters, limit: int, offset: int) -> tuple[list[Receipt], int]:
        conditions = _conditions(filters)
        query = (
            select(ReceiptRow)
            .where(*conditions)
            .order_by(ReceiptRow.created_at.desc(), ReceiptRow.id.desc())
            .limit(limit)
            .offset(offset)
        )
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql("BEGIN")
            total = session.scalar(select(func.count()).select_from(ReceiptRow).where(*conditions))
            return [_receipt(row) for row in session.scalars(query)], total or 0

    def summary(self, filters: ReceiptFilters) -> ReceiptSummary:
        duplicates = (
            select(func.count(DuplicateAttempt.id))
            .where(DuplicateAttempt.receipt_id == ReceiptRow.id)
            .scalar_subquery()
        )
        query = select(
            ReceiptRow.status,
            ReceiptRow.data["category"].as_string(),
            ReceiptRow.data["currency"].as_string(),
            ReceiptRow.data["total_amount"].as_string(),
            duplicates,
        ).where(*_conditions(filters))
        confirmed = pending = blocked = 0
        totals: dict[Category, Decimal] = defaultdict(Decimal)
        with self.sessions() as session:
            for status, category, currency, amount, attempts in session.execute(query).tuples():
                blocked += attempts
                if status == ReceiptStatus.CONFIRMED:
                    confirmed += 1
                    if currency == "MXN" and amount is not None:
                        totals[Category(category)] += Decimal(amount)
                elif status in {ReceiptStatus.NEEDS_REVIEW, ReceiptStatus.PENDING_CONFIRMATION}:
                    pending += 1
        return ReceiptSummary(
            total_confirmed_mxn=sum(totals.values(), Decimal(0)),
            confirmed_count=confirmed,
            pending_count=pending,
            blocked_duplicates=blocked,
            categories=[
                CategoryTotal(category=category, currency="MXN", total=totals[category])
                for category in Category
            ],
        )

    def confirmed(self, filters: ReceiptFilters, *, before: date | None = None) -> list[Receipt]:
        query = select(ReceiptRow).where(
            ReceiptRow.status == ReceiptStatus.CONFIRMED.value, *_conditions(filters)
        )
        document_date = ReceiptRow.data["receipt_date"].as_string()
        if before is not None:
            query = query.where(document_date < before.isoformat())
        with self.sessions() as session:
            return [
                _receipt(row)
                for row in session.scalars(query.order_by(document_date, ReceiptRow.id))
            ]

    def claim(self) -> WebhookDelivery | None:
        now = datetime.now(UTC)
        candidate = (
            select(WebhookRow.receipt_id)
            .where(WebhookRow.delivered_at.is_(None), WebhookRow.available_at <= now)
            .order_by(WebhookRow.available_at)
            .limit(1)
            .scalar_subquery()
        )
        with self.sessions.begin() as session:
            claimed = session.execute(
                update(WebhookRow)
                .where(WebhookRow.receipt_id == candidate)
                .values(attempts=WebhookRow.attempts + 1, available_at=now + timedelta(minutes=2))
                .returning(WebhookRow.receipt_id, WebhookRow.attempts)
            ).first()
            if claimed is None:
                return None
            receipt_id, attempt = claimed
            return WebhookDelivery(_receipt(self._get(session, UUID(receipt_id))), attempt)

    def delivered(self, receipt_id: UUID, attempt: int) -> None:
        self._update_delivery(receipt_id, attempt, delivered_at=datetime.now(UTC))

    def retry(self, receipt_id: UUID, attempt: int) -> None:
        delay = timedelta(seconds=min(3600, 5 * 2 ** min(attempt - 1, 10)))
        self._update_delivery(receipt_id, attempt, available_at=datetime.now(UTC) + delay)

    def _update_delivery(self, receipt_id: UUID, attempt: int, **values: datetime) -> None:
        with self.sessions.begin() as session:
            session.execute(
                update(WebhookRow)
                .where(
                    WebhookRow.receipt_id == str(receipt_id),
                    WebhookRow.attempts == attempt,
                    WebhookRow.delivered_at.is_(None),
                )
                .values(**values)
            )
