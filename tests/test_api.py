import asyncio
import csv
from io import BytesIO, StringIO
from uuid import uuid4

import httpx
import pytest
from conftest import StubExtractor, extraction_data, png
from fastapi.testclient import TestClient
from httpx2 import Response
from openpyxl import load_workbook
from pydantic import SecretStr

from reciboai.api.app import create_app
from reciboai.application.ports import ExtractionResult, Upload
from reciboai.config import Settings
from reciboai.infrastructure.storage import MAX_FILE_BYTES

API = "/api/receipts"


def upload(client: TestClient, data: bytes | None = None, name: str = "ticket.png") -> Response:
    return client.post(
        f"{API}/extract", files={"file": (name, data if data is not None else png(), "text/plain")}
    )


def test_demo_review_workflow_and_excel(client: TestClient, settings: Settings) -> None:
    assert client.get("/").status_code == 200
    assert "Comprobantes" in client.get("/").text
    assert client.get("/static/panel.js").status_code == 200
    assert client.get("/docs").status_code == 200
    assert client.get("/health").json() == {"status": "ok", "extraction_mode": "Extractor local"}
    assert (settings.data_dir / "reciboai.db").is_file()

    response = upload(client)
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert receipt["status"] == "NeedsReview"
    assert receipt["extraction_mode"] == "Modo Demo"
    assert "Modo Demo" in receipt["notes"]
    path = f"{API}/{receipt['id']}"
    assert client.get(path).json() == receipt
    page = client.get(API, params={"status": "NeedsReview", "limit": 1}).json()
    assert page == {"items": [receipt], "total": 1, "limit": 1, "offset": 0}
    original = client.get(f"{path}/file")
    assert original.content == png()
    assert original.headers["content-type"] == "image/png"
    assert original.headers["content-disposition"] == 'attachment; filename="ticket.png"'
    assert original.headers["cache-control"] == "no-store"
    assert client.get(f"{API}/export?format=csv").text.count(receipt["id"]) == 0

    update = {
        "category": "Alimentos",
        "total_amount": "168.25",
        "merchant_or_bank": "=Texto literal",
        "reference_or_folio": "00004",
        "status": "Confirmed",
    }
    confirmed = client.patch(path, json=update)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["total_amount"] == "168.25"
    assert client.patch(path, json={"status": "Confirmed"}).json() == confirmed.json()
    assert client.patch(path, json={"status": "Discarded"}).status_code == 409
    assert client.get(API, params={"status": "NeedsReview"}).json()["total"] == 0

    response = client.get(f"{API}/export?format=xlsx")
    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="reciboai.xlsx"'
    book = load_workbook(BytesIO(response.content))
    assert book.sheetnames == ["Resumen", "Detalle"]
    detail = book["Detalle"]
    assert detail.max_row == 2
    assert detail["E2"].value == 168.25
    assert "MXN" in detail["E2"].number_format
    assert detail["H2"].value == "00004"
    assert detail["C2"].value == "=Texto literal" and detail["C2"].data_type == "s"
    assert (
        book["Resumen"]["B2"].value
        == "=SUMIFS(Detalle!$E$2:$E$2,Detalle!$I$2:$I$2,$A2,Detalle!$F$2:$F$2,B$1)"
    )
    assert book["Resumen"]["B9"].value == "=SUM(B2:B8)"
    book.close()
    response = client.get(f"{API}/export?format=csv")
    rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0]["ID"] == receipt["id"]
    assert rows[0]["Comercio o banco"] == "'=Texto literal"
    assert rows[0]["Importe"] == "168.25"


def test_low_confidence_requires_review(client: TestClient) -> None:
    client.app.state.receipts.extractor = StubExtractor(extraction_data(confidence=0.74))
    response = upload(client)
    assert response.status_code == 201
    assert response.json()["status"] == "NeedsReview"


def test_sha256_dedup_skips_extraction_even_for_discarded_receipt(client: TestClient) -> None:
    extractor = StubExtractor(extraction_data())
    client.app.state.receipts.extractor = extractor
    first = upload(client).json()
    assert first["status"] == "PendingConfirmation"
    result = client.patch(f"{API}/{first['id']}", json={"status": "Discarded"})
    assert result.status_code == 200
    second = upload(client, name="otro.png")
    assert second.status_code == 409
    assert second.headers["content-type"] == "application/problem+json"
    assert second.json()["existing_receipt_id"] == first["id"]
    assert second.json()["duplicate_by"] == "sha256"
    assert extractor.calls == 1
    assert client.get(API).json()["total"] == 1


def test_spei_dedup_for_distinct_files_and_on_patch(client: TestClient, settings: Settings) -> None:
    client.app.state.receipts.extractor = StubExtractor(
        extraction_data(),
        extraction_data(reference_or_folio="００ Abc"),
        extraction_data(document_kind="PurchaseTicket"),
        extraction_data(reference_or_folio="ABC"),
    )
    first = upload(client).json()
    second = upload(client, png(b"\x22\x33\x44"))
    assert second.status_code == 409
    assert second.json()["duplicate_by"] == "reference_or_folio"
    assert second.json()["existing_receipt_id"] == first["id"]
    ticket = upload(client, png(b"\x11\x22\x33"))
    assert ticket.status_code == 201
    different = upload(client, png(b"\x66\x44\x88"))
    assert different.status_code == 201
    patch = client.patch(f"{API}/{ticket.json()['id']}", json={"document_kind": "SpeiTransfer"})
    assert patch.status_code == 409
    assert client.get(f"{API}/{ticket.json()['id']}").json()["document_kind"] == "PurchaseTicket"
    assert len(list((settings.data_dir / "files").iterdir())) == 3


def test_concurrent_uploads_use_database_uniqueness(settings: Settings) -> None:
    async def check() -> None:
        barrier = asyncio.Barrier(2)

        class ConcurrentExtractor(StubExtractor):
            async def extract(self, upload: Upload) -> ExtractionResult:
                await barrier.wait()
                return await super().extract(upload)

        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
            ) as client,
        ):
            app.state.receipts.extractor = ConcurrentExtractor(extraction_data(), extraction_data())
            requests = [
                client.post(f"{API}/extract", files={"file": ("ticket.png", png())})
                for _ in range(2)
            ]
            results = await asyncio.wait_for(asyncio.gather(*requests), timeout=10)
            assert sorted(result.status_code for result in results) == [201, 409]
            assert len(list((settings.data_dir / "files").iterdir())) == 1

    asyncio.run(check())


@pytest.mark.parametrize(
    ("data", "status"),
    [
        (b"", 415),
        (b"<html>pretends to be an image</html>", 415),
        (b"\x89PNG\r\n\x1a\n", 415),
        (b"%PDF-1.7" + b"\0" * MAX_FILE_BYTES, 413),
    ],
)
def test_rejects_invalid_files(client: TestClient, data: bytes, status: int) -> None:
    response = upload(client, data)
    assert response.status_code == status
    assert response.json()["status"] == status
    assert client.get(API).json()["total"] == 0


def test_rejects_oversize_request_without_content_length(client: TestClient) -> None:
    def chunks():
        for _ in range(10):
            yield b"x" * (1024 * 1024)

    response = client.post(
        f"{API}/extract",
        content=chunks(),
        headers={"Content-Type": "multipart/form-data; boundary=a"},
    )
    assert response.status_code == 413
    assert response.json()["type"].endswith("body-too-large")


def test_confirmation_rejects_incomplete_spei_but_accepts_correction(client: TestClient) -> None:
    client.app.state.receipts.extractor = StubExtractor(extraction_data(reference_or_folio=None))
    receipt = upload(client).json()
    assert receipt["status"] == "NeedsReview"
    path = f"{API}/{receipt['id']}"
    response = client.patch(path, json={"status": "Confirmed"})
    assert response.status_code == 422 and "folio SPEI" in response.json()["detail"]
    assert (
        client.patch(path, json={"status": "Confirmed", "reference_or_folio": "0012"}).status_code
        == 200
    )


def test_problem_details_for_validation_and_missing_id(client: TestClient) -> None:
    response = client.post(f"{API}/extract")
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "body.file"
    assert response.headers["x-request-id"] == response.json()["request_id"]
    assert client.get(f"{API}/{uuid4()}/file").status_code == 404
    assert client.get(f"{API}/export?format=gif").status_code == 422


def test_optional_basic_auth_and_cross_origin_write(settings: Settings) -> None:
    settings.web_password = SecretStr("test-password")
    with TestClient(create_app(settings)) as client:
        assert client.get("/").status_code == 401
        assert client.get(API).status_code == 401
        assert client.get("/health").status_code == 200
        auth = (settings.web_username, "test-password")
        assert client.get(API, auth=auth).status_code == 200
        result = client.post(
            f"{API}/extract", auth=auth, headers={"Origin": "https://other.example"}
        )
        assert result.status_code == 403


def test_confirmed_data_survives_restart(settings: Settings) -> None:
    with TestClient(create_app(settings)) as first:
        identifier = upload(first).json()["id"]
        assert first.patch(f"{API}/{identifier}", json={"status": "Confirmed"}).status_code == 200
    with TestClient(create_app(settings)) as second:
        assert second.get(f"{API}/{identifier}").json()["status"] == "Confirmed"
        assert second.get(f"{API}/{identifier}/file").content == png()
        assert upload(second).status_code == 409
