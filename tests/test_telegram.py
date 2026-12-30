import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

from conftest import png
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from reciboai.infrastructure.telegram import TelegramBotRunner


def test_telegram_capture_category_confirmation_summary_and_excel(client: TestClient) -> None:
    service = client.app.state.receipts
    runner = TelegramBotRunner("123456:local-test-token", frozenset({42}), service)
    data = png()
    document = SimpleNamespace(file_id="photo-1", file_name="ticket.png", file_size=len(data))
    message = SimpleNamespace(
        document=document,
        photo=[],
        reply_text=AsyncMock(),
        reply_document=AsyncMock(),
    )
    remote = SimpleNamespace(
        file_size=len(data), download_as_bytearray=AsyncMock(return_value=bytearray(data))
    )
    context = SimpleNamespace(bot=SimpleNamespace(get_file=AsyncMock(return_value=remote)))
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=42), effective_message=message)

    async def flow() -> None:
        await runner.receive_file(update, context)
        context.bot.get_file.assert_awaited_once_with("photo-1")
        sent = message.reply_text.call_args
        assert "Modo Demo" in sent.args[0]
        buttons = sent.kwargs["reply_markup"].inline_keyboard
        assert [button.text for row in buttons for button in row] == [
            "✅ Confirmar",
            "❌ Descartar",
            "🔄 Cambiar categoría",
        ]
        confirm = buttons[0][0].callback_data
        category = buttons[1][0].callback_data
        query = SimpleNamespace(
            data=category,
            answer=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        update.callback_query = query
        await runner.callback(update, context)
        categories = query.edit_message_reply_markup.call_args.kwargs[
            "reply_markup"
        ].inline_keyboard
        query.data = categories[0][0].callback_data
        await runner.callback(update, context)
        assert "Alimentos" in query.edit_message_text.call_args.args[0]
        query.data = confirm
        await runner.callback(update, context)
        assert "Confirmado" in query.edit_message_text.call_args.args[0]
        receipt_id = UUID(confirm.split(":")[1])
        assert client.get(f"/api/receipts/{receipt_id}").json()["status"] == "Confirmed"
        await runner.summary_command(update, context)
        assert "Alimentos · 125.50 MXN" in message.reply_text.call_args.args[0]
        await runner.excel_command(update, context)
        result = message.reply_document.call_args.kwargs
        assert result["filename"] == "reciboai.xlsx"
        book = load_workbook(BytesIO(result["document"].getvalue()))
        assert book["Detalle"]["I2"].value == "Alimentos"
        book.close()

        update.effective_chat.id = -43
        await runner.receive_file(update, context)
        assert "no está autorizado" in message.reply_text.call_args.args[0]
        assert context.bot.get_file.await_count == 1

    asyncio.run(flow())
