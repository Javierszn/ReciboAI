import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
from uuid import UUID

from starlette.concurrency import run_in_threadpool
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from reciboai.application.dto import ReceiptPatch
from reciboai.application.errors import FileTooLarge, ReceiptError
from reciboai.application.service import FINAL_STATUSES, ReceiptService
from reciboai.domain.receipts import Category, Receipt, ReceiptSource, ReceiptStatus
from reciboai.infrastructure.storage import MAX_FILE_BYTES

logger = logging.getLogger(__name__)
STATUS_LABELS = {
    ReceiptStatus.PENDING_CONFIRMATION: "Por confirmar",
    ReceiptStatus.NEEDS_REVIEW: "Requiere revisión",
    ReceiptStatus.CONFIRMED: "Confirmado",
    ReceiptStatus.DISCARDED: "Descartado",
}


class TelegramBotRunner:
    def __init__(self, token: str, allowed_chats: frozenset[int], service: ReceiptService) -> None:
        self.service = service
        self.allowed_chats = allowed_chats
        self.app = Application.builder().token(token).build()
        self.app.add_handler(CommandHandler("start", self.start_command))
        self.app.add_handler(CommandHandler("resumen", self.summary_command))
        self.app.add_handler(CommandHandler("excel", self.excel_command))
        self.app.add_handler(
            MessageHandler(filters.PHOTO | filters.Document.ALL, self.receive_file)
        )
        self.app.add_handler(CallbackQueryHandler(self.callback, pattern=r"^r:[0-9a-f]{32}:.+$"))
        self.app.add_error_handler(self.handle_error)

    @property
    def running(self) -> bool:
        return self.app.updater is not None and self.app.updater.running

    @asynccontextmanager
    async def polling(self) -> AsyncIterator[None]:
        updater = self.app.updater
        if updater is None:
            raise RuntimeError("Telegram polling is not available")
        if not self.allowed_chats:
            logger.warning("telegram_allowlist_empty")
        async with self.app:
            await self.app.start()
            try:
                await updater.start_polling(
                    allowed_updates=("message", "callback_query"), bootstrap_retries=0
                )
                logger.info("telegram_polling_started")
                yield
            finally:
                try:
                    if updater.running:
                        await updater.stop()
                finally:
                    await self.app.stop()

    def _allowed(self, update: Update) -> bool:
        chat = update.effective_chat
        return chat is not None and (not self.allowed_chats or chat.id in self.allowed_chats)

    async def _message(self, update: Update) -> Message | None:
        message = update.effective_message
        if message is not None and not self._allowed(update):
            await message.reply_text("Este chat no está autorizado para usar ReciboAI.")
            return None
        return message

    async def start_command(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        if message := await self._message(update):
            await message.reply_text(
                f"ReciboAI · {self.service.mode.value}\n\n"
                "Envía una foto, un PDF o un XML CFDI 4.0 de hasta 8 MB. "
                "Revisa los datos y confirma el comprobante.\n\n"
                "/resumen · Gastos confirmados del mes\n/excel · Descargar el registro"
            )

    async def summary_command(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        if message := await self._message(update):
            month, totals = await run_in_threadpool(self.service.monthly_summary)
            lines = [
                f"{item.category.label} · {item.total:,.2f} {item.currency}" for item in totals
            ]
            await message.reply_text(
                f"Confirmados · {month:%Y-%m}\n\n"
                + (
                    "\n".join(lines)
                    if lines
                    else "Aún no hay comprobantes confirmados para este mes."
                )
            )

    async def excel_command(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        if message := await self._message(update):
            data = await run_in_threadpool(self.service.export, "xlsx")
            await message.reply_document(document=BytesIO(data), filename="reciboai.xlsx")

    async def receive_file(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = await self._message(update)
        if message is None:
            return
        media = message.document or (message.photo[-1] if message.photo else None)
        if media is None:
            return
        name = (
            message.document.file_name if message.document is not None else "foto.jpg"
        ) or "comprobante"
        try:
            if media.file_size is not None and media.file_size > MAX_FILE_BYTES:
                raise FileTooLarge("El archivo debe pesar como máximo 8 MB.")
            remote = await context.bot.get_file(media.file_id)
            if remote.file_size is not None and remote.file_size > MAX_FILE_BYTES:
                raise FileTooLarge("El archivo debe pesar como máximo 8 MB.")
            data = await remote.download_as_bytearray()
            receipt = await self.service.extract(name, bytes(data), ReceiptSource.TELEGRAM)
        except ReceiptError as exc:
            await message.reply_text(str(exc))
        else:
            await message.reply_text(self._card(receipt), reply_markup=self._actions(receipt))

    async def callback(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or not isinstance(query.data, str):
            return
        if not self._allowed(update):
            await query.answer("Este chat no está autorizado.", show_alert=True)
            return
        await query.answer()
        _prefix, identifier, action = query.data.split(":", 2)
        receipt_id = UUID(identifier)
        try:
            if action == "categories":
                receipt = await run_in_threadpool(self.service.get, receipt_id)
                if receipt.status not in FINAL_STATUSES:
                    keyboard = [
                        [
                            InlineKeyboardButton(
                                category.label, callback_data=f"r:{identifier}:cat:{category}"
                            )
                        ]
                        for category in Category
                    ]
                    keyboard.append(
                        [InlineKeyboardButton("Volver", callback_data=f"r:{identifier}:back")]
                    )
                    await query.edit_message_reply_markup(
                        reply_markup=InlineKeyboardMarkup(keyboard)
                    )
                    return
            elif action in {"confirm", "discard"}:
                status = ReceiptStatus.CONFIRMED if action == "confirm" else ReceiptStatus.DISCARDED
                receipt = await run_in_threadpool(
                    self.service.patch, receipt_id, ReceiptPatch(status=status)
                )
            elif action.startswith("cat:") and action[4:] in {
                category.value for category in Category
            }:
                patch = ReceiptPatch(category=Category(action[4:]))
                receipt = await run_in_threadpool(self.service.patch, receipt_id, patch)
            elif action == "back":
                receipt = await run_in_threadpool(self.service.get, receipt_id)
            else:
                return
        except ReceiptError as exc:
            if isinstance(query.message, Message):
                await query.message.reply_text(
                    f"{exc}\nPuedes corregir los datos desde el panel web."
                )
            return
        await query.edit_message_text(self._card(receipt), reply_markup=self._actions(receipt))

    async def handle_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.error("telegram_update_failed", extra={"error_type": type(context.error).__name__})
        if (
            isinstance(update, Update)
            and self._allowed(update)
            and update.effective_message is not None
        ):
            await update.effective_message.reply_text(
                "No se pudo completar la operación. Intenta nuevamente."
            )

    @staticmethod
    def _card(receipt: Receipt) -> str:
        data = receipt.data
        amount = (
            f"{data.total_amount:,.2f} {data.currency or ''}"
            if data.total_amount is not None
            else "—"
        )
        heading = f"{receipt.mode.value} · {STATUS_LABELS[receipt.status]}"
        lines = [
            heading,
            "",
            data.merchant_or_bank or "Comercio o banco sin identificar",
            f"{data.receipt_date or 'Sin fecha'} · {amount}",
            f"Categoría · {data.category.label}",
        ]
        if data.reference_or_folio:
            lines.append(f"Folio · {data.reference_or_folio}")
        if data.tax_id_or_rfc:
            lines.append(f"RFC · {data.tax_id_or_rfc}")
        lines.append(f"Confianza · {data.confidence:.0%}")
        if data.notes:
            lines.extend(("", data.notes))
        return "\n".join(lines)

    @staticmethod
    def _actions(receipt: Receipt) -> InlineKeyboardMarkup | None:
        if receipt.status in FINAL_STATUSES:
            return None
        prefix = f"r:{receipt.id.hex}:"
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ Confirmar", callback_data=prefix + "confirm"),
                    InlineKeyboardButton("❌ Descartar", callback_data=prefix + "discard"),
                ],
                [InlineKeyboardButton("🔄 Cambiar categoría", callback_data=prefix + "categories")],
            ]
        )
