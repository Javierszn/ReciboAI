import asyncio
import json
from base64 import b64decode
from decimal import Decimal

import httpx
import pytest
from conftest import extraction_data, png

from reciboai.application.errors import ExtractionUnavailable, InvalidExtraction
from reciboai.application.ports import Upload
from reciboai.domain.receipts import DocumentKind, ReceiptData
from reciboai.infrastructure.extractors import GeminiReceiptExtractor

FILE = Upload("ticket.png", "image/png", png())


def gemini_response(text: str, finish_reason: str = "STOP") -> dict:
    return {
        "candidates": [
            {
                "finishReason": finish_reason,
                "content": {
                    "parts": [
                        {"text": "no incluir", "thought": True},
                        {"text": text[:20]},
                        {"text": text[20:]},
                    ]
                },
            }
        ]
    }


def extract(handler) -> ReceiptData:
    async def run() -> ReceiptData:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            extractor = GeminiReceiptExtractor(client, "test-key", "test-model")
            return (await extractor.extract(FILE)).data

    return asyncio.run(run())


def test_gemini_multimodal_request_and_valid_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1beta/models/test-model:generateContent"
        assert request.headers["x-goog-api-key"] == "test-key" and not request.url.query
        body = json.loads(request.content)
        inline = body["contents"][0]["parts"][0]["inlineData"]
        assert inline["mimeType"] == "image/png" and b64decode(inline["data"]) == FILE.content
        config = body["generationConfig"]
        assert config["responseMimeType"] == "application/json"
        schema = config["responseJsonSchema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == ReceiptData.model_fields.keys()
        return httpx.Response(200, json=gemini_response(extraction_data().model_dump_json()))

    result = extract(handler)
    assert result.document_kind is DocumentKind.SPEI_TRANSFER
    assert result.total_amount == Decimal("2800.20")
    assert result.receipt_date.isoformat() == "2026-04-14"


@pytest.mark.parametrize(
    "changes",
    [
        {"document_kind": "desconocido"},
        {"confidence": 1.01},
        {"confidence": "0.95"},
        {"total_amount": "1,500 MXN"},
        {"total_amount": "0.001"},
        {"receipt_date": "14/04/2026"},
        {"extra": 42},
        {"category": None},
        {"currency": "mxn"},
    ],
)
def test_gemini_rejects_invalid_fields(changes: dict) -> None:
    payload = extraction_data().model_dump(mode="json") | changes
    with pytest.raises(InvalidExtraction):
        extract(lambda _: httpx.Response(200, json=gemini_response(json.dumps(payload))))


@pytest.mark.parametrize(
    "payload",
    [
        {},
        gemini_response("```json\n{}\n```"),
        gemini_response("{}"),
        gemini_response(extraction_data().model_dump_json(), finish_reason="MAX_TOKENS"),
    ],
)
def test_gemini_rejects_invalid_envelopes_and_incomplete_json(payload: dict) -> None:
    with pytest.raises(InvalidExtraction):
        extract(lambda _: httpx.Response(200, json=payload))


def test_gemini_quota_error_is_actionable() -> None:
    with pytest.raises(ExtractionUnavailable, match="cuota"):
        extract(lambda _: httpx.Response(429))
