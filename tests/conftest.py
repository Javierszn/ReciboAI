import struct
import zlib
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reciboai.api.app import create_app
from reciboai.application.ports import ExtractionResult, Upload
from reciboai.config import Settings
from reciboai.domain.receipts import ExtractionMode, ReceiptData


def png(rgb: bytes = b"\x29\x55\x3a") -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\x00" + rgb))
        + chunk(b"IEND", b"")
    )


def extraction_data(**fields: object) -> ReceiptData:
    return ReceiptData.model_validate(
        {
            "document_kind": "SpeiTransfer",
            "merchant_or_bank": "Banco de prueba",
            "receipt_date": "2026-04-14",
            "total_amount": Decimal("2800.20"),
            "currency": "MXN",
            "tax_id_or_rfc": None,
            "reference_or_folio": "00-ABC",
            "category": "Renta",
            "confidence": 0.94,
            "notes": None,
        }
        | fields
    )


class StubExtractor:
    mode = ExtractionMode.GEMINI

    def __init__(self, *results: ReceiptData) -> None:
        self.results = iter(results)
        self.calls = 0

    async def extract(self, _: Upload) -> ExtractionResult:
        self.calls += 1
        return ExtractionResult(next(self.results), self.mode)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "AppData",
        gemini_api_key=None,
        telegram_bot_token=None,
        webhook_url=None,
        web_password=None,
        min_confidence=0.75,
    )


@pytest.fixture
def client(settings: Settings):
    with TestClient(create_app(settings)) as test_client:
        yield test_client
